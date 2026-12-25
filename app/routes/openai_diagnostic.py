from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session
from urllib.parse import urlsplit

from app.database.session import get_db
from app.services.ai_usage_service import AIUsageTracker
from fastapi.responses import JSONResponse

from app.ai.provider import create_ai_client
from app.config.settings import get_settings
from app.dependencies.admin_auth import get_admin_user
from app.models.user import User

logger = logging.getLogger(__name__)
router = APIRouter(tags=["openai-diagnostic"])

TEST_MESSAGE = "Hello from CHAZY"


@router.get("/test-ai")
@router.get("/test-openai")
async def test_openai(admin: User = Depends(get_admin_user), db: Session = Depends(get_db)) -> JSONResponse:
    """Diagnostic request to the configured OpenAI-compatible AI provider."""
    settings = get_settings()
    if getattr(settings, "colab_relay_enabled", False):
        return await _test_colab_relay(admin, db, settings)
    api_key = (settings.openai_api_key or "").strip()
    model = (settings.openai_model or "").strip() or "gpt-4.1-mini"

    if not api_key:
        logger.info("AI diagnostic using the built-in English coach; no external API key is configured")
        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "message": TEST_MESSAGE,
                "model": "confidence-coach-rules",
                "response_source": "rules_based",
                "fallback_used": True,
                "api": "built_in_english_coach",
                "configured_model": "confidence-coach-rules",
                "duration_ms": 0,
                "output_text": "The built-in Confidence English coach is ready.",
                "usage": None,
                "error": None,
            },
        )

    from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAIError

    client = None
    request_payload: dict[str, Any] = {
        "model": model,
        "messages": [
            {"role": "system", "content": "You are CHAZY. Reply briefly and clearly."},
            {"role": "user", "content": TEST_MESSAGE},
        ],
        "temperature": 0.2,
        "max_tokens": 80,
    }

    started_at = time.perf_counter()
    tracker = AIUsageTracker(db, admin.id)
    reservation = tracker.reserve(tokens_per_attempt=450, max_attempts=1,
                                  provider=urlsplit(getattr(settings, "ai_base_url", None) or "").hostname or "api.openai.com",
                                  model=model, lease_seconds=min(settings.openai_timeout_seconds, 120) + 35)
    if reservation is None:
        return JSONResponse(status_code=429, content={"ok": False, "error": {"message": "AI usage budget is unavailable."}})
    attempts = 0
    tracked_usage = None

    try:
        client = create_ai_client(timeout=settings.openai_timeout_seconds, max_retries=0)
        logger.info("AI diagnostic started model=%s", model)
        attempts = 1
        response = await asyncio.wait_for(client.chat.completions.create(**request_payload),
                                          timeout=min(settings.openai_timeout_seconds, 120) + 1)
        duration_ms = int((time.perf_counter() - started_at) * 1000)
        usage = getattr(response, "usage", None)
        if usage is not None and hasattr(usage, "model_dump"):
            usage = usage.model_dump(mode="json")
        if isinstance(usage, dict):
            tracked_usage = usage
        elif usage is not None:
            tracked_usage = {key: getattr(usage, key, None) for key in
                             ("prompt_tokens", "completion_tokens", "total_tokens")}
        response_model = getattr(response, "model", None) or model
        output_text = _extract_response_text(response)

        logger.info("AI diagnostic completed model=%s duration_ms=%s", response_model, duration_ms)

        return JSONResponse(
            status_code=200,
            content={
                "ok": True,
                "message": TEST_MESSAGE,
                "api": "chat_completions",
                "model": response_model,
                "response_source": "openai_compatible",
                "fallback_used": False,
                "configured_model": model,
                "duration_ms": duration_ms,
                "output_text": output_text,
                "usage": usage,
                "error": None,
            },
        )
    except APIStatusError as exc:
        return _openai_error_response(
            model=model,
            started_at=started_at,
            error_type="provider_http_error",
            status_code=502,
        )
    except APITimeoutError as exc:
        return _openai_error_response(
            model=model,
            started_at=started_at,
            error_type="api_timeout_error",
            status_code=504,
        )
    except APIConnectionError as exc:
        return _openai_error_response(
            model=model,
            started_at=started_at,
            error_type="api_connection_error",
            status_code=502,
        )
    except OpenAIError as exc:
        return _openai_error_response(
            model=model,
            started_at=started_at,
            error_type="openai_error",
            status_code=502,
        )
    except Exception as exc:
        return _openai_error_response(
            model=model,
            started_at=started_at,
            error_type="unexpected_error",
            status_code=500,
        )
    finally:
        tracker.finish(reservation, attempts, tracked_usage)
        if client is not None:
            try:
                await client.close()
            except Exception as close_error:
                logger.warning("AI diagnostic client cleanup failed error_class=%s", close_error.__class__.__name__)


async def _test_colab_relay(admin: User, db: Session, settings) -> JSONResponse:
    """Exercise the same relay, validation and quota path used by chat."""
    from app.ai.english_learning_pipeline import EnglishLearningPipeline
    from app.ai.openai_service import OpenAIService
    from app.services.colab_relay import MODEL_ID

    started_at = time.perf_counter()
    service = OpenAIService()
    try:
        result = await service.generate_learning_response(
            system_prompt='You are an English coach. Return JSON with string fields '
                          'correction, explanation, reply, suggested_topic, vocabulary, confidence_tip.',
            grammar_analysis=EnglishLearningPipeline().analyze(TEST_MESSAGE),
            coaching_context={},
            usage_tracker=AIUsageTracker(db, admin.id),
        )
        return JSONResponse(status_code=503 if result.fallback_used else 200, content={
            "ok": not result.fallback_used,
            "message": TEST_MESSAGE,
            "api": "colab_relay",
            "model": result.model,
            "configured_model": MODEL_ID,
            "response_source": result.source,
            "fallback_used": result.fallback_used,
            "duration_ms": int((time.perf_counter() - started_at) * 1000),
            "output_text": None if result.fallback_used else result.text,
            "usage": result.usage,
            "error": {"type": result.error_type or "relay_unavailable",
                      "message": "The Colab worker could not complete the diagnostic."}
                     if result.fallback_used else None,
        })
    finally:
        await service.close()


def _openai_error_response(
    *,
    model: str,
    started_at: float,
    error_type: str,
    status_code: int,
) -> JSONResponse:
    duration_ms = int((time.perf_counter() - started_at) * 1000)
    logger.warning(
        "AI diagnostic failed model=%s duration_ms=%s error_type=%s",
        model,
        duration_ms,
        error_type,
    )
    return JSONResponse(
        status_code=status_code,
        content={
            "ok": False,
            "message": TEST_MESSAGE,
            "api": "chat_completions",
            "model": model,
            "response_source": "openai_compatible",
            "fallback_used": False,
            "configured_model": model,
            "duration_ms": duration_ms,
            "usage": None,
            "error": {
                "type": error_type,
                "message": "The configured AI provider could not complete the diagnostic request.",
            },
        },
    )


def _extract_response_text(response: Any) -> str:
    choices = getattr(response, "choices", None) or []
    if choices:
        content = getattr(getattr(choices[0], "message", None), "content", None)
        if isinstance(content, str):
            return content
    parts: list[str] = []
    for output_item in getattr(response, "output", []) or []:
        for content_item in getattr(output_item, "content", []) or []:
            text = getattr(content_item, "text", None)
            if text:
                parts.append(str(text))
    return "".join(parts)
