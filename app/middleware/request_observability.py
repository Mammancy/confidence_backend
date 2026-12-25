"""Log request outcomes without query strings, tokens or payloads."""
import logging
from time import perf_counter
from uuid import uuid4

logger = logging.getLogger("confidence.requests")


class RequestObservabilityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request_id = str(uuid4())
        started = perf_counter()
        status = 500

        async def observed_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                message = dict(message)
                message["headers"] = list(message.get("headers", [])) + [(b"x-request-id", request_id.encode())]
            await send(message)

        try:
            await self.app(scope, receive, observed_send)
        finally:
            route = getattr(scope.get("route"), "path", "unmatched")
            logger.info("request_id=%s method=%s route=%s status=%s duration_ms=%s",
                        request_id, scope["method"], route, status, round((perf_counter() - started) * 1000))
