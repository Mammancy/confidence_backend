"""Single-process, development-only bridge for a private Colab worker."""
import asyncio
import secrets
from types import SimpleNamespace
from uuid import uuid4

from fastapi import HTTPException

from app.config.settings import get_settings

MODEL_ID = "Qwen/Qwen3-4B-Instruct-2507"
FIELDS = ("correction", "explanation", "reply", "suggested_topic", "vocabulary", "confidence_tip")


def validate_relay_configuration() -> None:
    settings = get_settings()
    if not settings.colab_relay_enabled:
        return
    if settings.environment.strip().lower() not in {"development", "test", "testing"}:
        raise RuntimeError("The Colab relay is restricted to development and test environments.")
    if len((settings.colab_relay_token or "").strip()) < 32:
        raise RuntimeError("COLAB_RELAY_TOKEN must contain at least 32 characters.")


def authorize_worker(authorization: str | None) -> None:
    settings = get_settings()
    if not settings.colab_relay_enabled or settings.environment.strip().lower() not in {"development", "test", "testing"}:
        raise HTTPException(status_code=404, detail="Not found.")
    token = (settings.colab_relay_token or "").strip()
    if len(token) < 32 or not authorization or not secrets.compare_digest(
        authorization.encode(), ("Bearer " + token).encode()
    ):
        raise HTTPException(status_code=401, detail="Worker authentication required.")


class ColabRelay:
    def __init__(self):
        self.queue: asyncio.Queue = asyncio.Queue(maxsize=32)
        self.pending: dict[str, asyncio.Future] = {}
        self._loop = None

    def _ensure_loop(self):
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            if self.pending:
                raise RuntimeError("Colab relay cannot span event loops.")
            self.queue = asyncio.Queue(maxsize=32)
            self._loop = loop

    async def generate(self, messages: list[dict], max_tokens: int):
        self._ensure_loop()
        if sum(len(str(m.get("content", ""))) for m in messages) > 48000:
            raise ValueError("Colab relay input is too large.")
        if self.queue.full():
            active = []
            while not self.queue.empty():
                job = self.queue.get_nowait()
                future = self.pending.get(job["job_id"])
                if future is not None and not future.done():
                    active.append(job)
            for job in active:
                self.queue.put_nowait(job)
        if len(self.pending) >= 32 or self.queue.full():
            raise RuntimeError("Colab relay is busy.")
        job_id = str(uuid4())
        future = asyncio.get_running_loop().create_future()
        self.pending[job_id] = future
        self.queue.put_nowait({"job_id": job_id, "messages": messages, "max_tokens": max_tokens})
        try:
            result = await future
            if result is None:
                raise RuntimeError("Colab worker could not generate a response.")
            import json
            return SimpleNamespace(
                id="colab-" + job_id, model=MODEL_ID, usage=None,
                choices=[SimpleNamespace(message=SimpleNamespace(content=json.dumps(result)), finish_reason="stop")],
            )
        finally:
            self.pending.pop(job_id, None)

    async def next_job(self, timeout: float = 15):
        self._ensure_loop()
        deadline = asyncio.get_running_loop().time() + timeout
        while True:
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return None
            try:
                job = await asyncio.wait_for(self.queue.get(), remaining)
            except asyncio.TimeoutError:
                return None
            future = self.pending.get(job["job_id"])
            if future is not None and not future.done():
                return job

    def complete(self, job_id: str, result: dict | None) -> bool:
        self._ensure_loop()
        future = self.pending.get(job_id)
        if future is None or future.done():
            return False
        future.set_result(result)
        return True


relay = ColabRelay()
