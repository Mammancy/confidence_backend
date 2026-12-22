from __future__ import annotations

from openai import AsyncOpenAI

from app.config.settings import get_settings


def create_ai_client(*, timeout: float | None = None, max_retries: int = 0) -> AsyncOpenAI:
    """Create an OpenAI SDK client for OpenAI or an OpenAI-compatible provider."""
    settings = get_settings()
    base_url = (settings.ai_base_url or "").strip()
    headers = {}
    if "openrouter.ai" in base_url.lower():
        if settings.ai_site_url:
            headers["HTTP-Referer"] = settings.ai_site_url
        if settings.ai_app_name:
            headers["X-OpenRouter-Title"] = settings.ai_app_name

    kwargs = {
        "api_key": (settings.openai_api_key or "").strip(),
        "max_retries": max_retries,
    }
    if base_url:
        kwargs["base_url"] = base_url
    if headers:
        kwargs["default_headers"] = headers
    if timeout is not None:
        kwargs["timeout"] = timeout
    return AsyncOpenAI(**kwargs)
