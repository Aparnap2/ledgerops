"""Origin guard for cookie-authenticated state changes.

Because credentials ride on cookies, a cross-site form post would otherwise be
able to act as the signed-in user. Every unsafe request must either carry no
Origin (same-origin navigations, non-browser clients) or an Origin that is
explicitly allowed.
"""

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "TRACE"})


class OriginGuardMiddleware:
    def __init__(self, app: ASGIApp, allowed_origins: list[str]) -> None:
        self.app = app
        self.allowed_origins = set(allowed_origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] in SAFE_METHODS:
            await self.app(scope, receive, send)
            return

        origin = Headers(scope=scope).get("origin")
        if origin is not None and origin not in self.allowed_origins:
            response = JSONResponse(
                status_code=403,
                content={
                    "error": {
                        "code": "ORIGIN_NOT_ALLOWED",
                        "message": "Request origin is not allowed.",
                        "request_id": scope.get("state", {}).get("request_id", "unknown"),
                        "details": {},
                    }
                },
            )
            await response(scope, receive, send)
            return

        await self.app(scope, receive, send)
