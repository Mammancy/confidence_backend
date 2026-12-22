"""Full FastAPI backend for access-controlled, synthetic-only staging.

The free Render filesystem and generated JWT key are ephemeral. Never use this
entry point for production or real learner data.
"""
import os
import secrets

if os.getenv("ENVIRONMENT", "development").lower() not in {"development", "test", "testing"}:
    raise RuntimeError("This entry point is restricted to development staging.")

_staging_key = os.getenv("STAGING_ACCESS_KEY", "").strip()
if len(_staging_key) < 32 or _staging_key == os.getenv("COLAB_RELAY_TOKEN", "").strip():
    raise RuntimeError("Set a distinct STAGING_ACCESS_KEY of at least 32 characters.")

os.environ.setdefault("JWT_SECRET_KEY", secrets.token_urlsafe(48))
os.environ.setdefault("DATABASE_URL", "sqlite:///./confidence_staging.db")

from app.main import app as backend_app  # noqa: E402
from synthetic_demo import synthetic_chat  # noqa: E402

# Keep the existing authenticated synthetic smoke test available to the notebook.
backend_app.add_api_route("/api/v1/colab-demo/chat/{sample}", synthetic_chat, methods=["POST"])


class StagingAccessGate:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        method = scope.get("method", "")
        public = (scope["type"] == "http" and (
            (method == "GET" and path in {"/api/v1/health", "/api/v1/colab-relay/jobs/next"})
            or (method == "POST" and path == "/api/v1/colab-relay/jobs/result")
            or (method == "POST" and path in {
                "/api/v1/colab-demo/chat/greeting", "/api/v1/colab-demo/chat/grammar",
                "/api/v1/colab-demo/chat/conversation",
            })
        ))
        headers = dict(scope.get("headers", []))
        supplied = headers.get(b"x-confidence-staging-key", b"")
        if public or secrets.compare_digest(supplied, _staging_key.encode()):
            return await self.app(scope, receive, send)
        if scope["type"] == "websocket":
            return await send({"type": "websocket.close", "code": 1008})
        await send({"type": "http.response.start", "status": 403,
                    "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": b'{"detail":"Staging access required."}'})


app = StagingAccessGate(backend_app)
