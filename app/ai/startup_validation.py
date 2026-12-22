from __future__ import annotations

import logging

from openai import OpenAIError

from app.ai.provider import create_ai_client
from app.config.settings import ENV_FILE, get_settings

logger = logging.getLogger(__name__)
PLACEHOLDER_MODEL_IDS = {"provider/model-slug", "model-slug", "your-model", "your-model-id"}


def validate_ai_model_configuration() -> None:
    """Reject documented placeholder model names before any provider request."""
    settings = get_settings()
    model = (settings.openai_model or "").strip()
    if settings.openai_api_key and model.lower() in PLACEHOLDER_MODEL_IDS:
        raise RuntimeError("AI_MODEL is still a placeholder. Set it to a valid model identifier before enabling an AI provider key.")


async def validate_openai_startup_configuration() -> bool:
    """Validate the configured OpenAI-compatible AI provider at startup."""
    validate_ai_model_configuration()
    from app.services.colab_relay import validate_relay_configuration
    validate_relay_configuration()
    settings = get_settings()
    if getattr(settings, "colab_relay_enabled", False):
        logger.info("Development Colab relay enabled.")
        return True
    api_key = (settings.openai_api_key or "").strip()
    model = (settings.openai_model or "").strip() or "gpt-4.1-mini"
    provider_url = settings.ai_base_url or "https://api.openai.com/v1"

    logger.info(
        "AI startup validation started env_file=%s model=%s base_url=%s",
        ENV_FILE,
        model,
        provider_url,
    )

    if not api_key:
        logger.info(
            "No external AI key configured; using the built-in English coach. env_file=%s",
            ENV_FILE,
        )
        return True

    if not settings.openai_startup_client_check:
        logger.info(
            "AI startup validation passed: API key is present. Client initialization deferred until first AI request. model=%s",
            model,
        )
        return True

    client = None
    try:
        client = create_ai_client()
        logger.info("AI startup validation passed: provider client initialized. model=%s", model)
        return True
    except OpenAIError as exc:
        logger.error("AI startup validation failed during client initialization. model=%s error_type=%s", model, type(exc).__name__)
        return False
    except Exception as exc:
        logger.error("AI startup validation failed unexpectedly. model=%s error_type=%s", model, type(exc).__name__)
        return False
    finally:
        if client is not None:
            await client.close()
