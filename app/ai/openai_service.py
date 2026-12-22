from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from openai import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AsyncOpenAI,
    RateLimitError,
)

from app.ai.english_learning_pipeline import GrammarAnalysis
from app.ai.provider import create_ai_client
from app.config.settings import get_settings

logger = logging.getLogger(__name__)
LearningResponse = dict[str, str]
FallbackResponseFactory = Callable[[], LearningResponse]


@dataclass(frozen=True)
class OpenAIServiceResult:
    text: str
    source: str
    fallback_used: bool
    attempts: int
    model: str
    learning_response: LearningResponse
    response_id: str | None = None
    response_status: str | None = None
    error_type: str | None = None
    error_message: str | None = None
    usage: dict[str, Any] | None = None


class OpenAIService:
    """Provider-agnostic AI service for CHAZY English speaking coach responses."""

    REQUIRED_KEYS = ("correction", "explanation", "reply", "suggested_topic", "vocabulary", "confidence_tip")
    GROQ_GPT_OSS_MODELS = {"openai/gpt-oss-20b", "openai/gpt-oss-120b"}
    MAX_RETRY_AFTER_SECONDS = 3.0

    def __init__(self) -> None:
        settings = get_settings()
        from app.services.colab_relay import MODEL_ID, validate_relay_configuration
        validate_relay_configuration()
        self._relay_enabled = getattr(settings, "colab_relay_enabled", False)
        self._api_key = (settings.openai_api_key or "").strip() or None
        self._model = MODEL_ID if self._relay_enabled else ((settings.openai_model or "").strip() or "gpt-4.1-mini")
        self._base_url = (settings.ai_base_url or "").strip().rstrip("/")
        self._is_groq = urlsplit(self._base_url).hostname == "api.groq.com"
        self._is_groq_gpt_oss = self._is_groq and self._model in self.GROQ_GPT_OSS_MODELS
        self._timeout_seconds = max(float(settings.openai_timeout_seconds), 1.0)
        self._max_retries = max(int(settings.openai_max_retries), 0)
        self._retry_base_delay_seconds = max(float(settings.openai_retry_base_delay_seconds), 0.1)
        self._client = create_ai_client(timeout=self._timeout_seconds, max_retries=0) if self._api_key and not self._relay_enabled else None
        self._log(
            logging.INFO,
            "openai_service_initialized",
            configured=bool(self._client),
            model=self._model,
            timeout_seconds=self._timeout_seconds,
            max_retries=self._max_retries,
            retry_base_delay_seconds=self._retry_base_delay_seconds,
            api="chat_completions",
            mode="english_learning_pipeline",
        )

    @property
    def is_configured(self) -> bool:
        return self._relay_enabled or bool(self._api_key and self._client)

    async def generate_learning_response(
        self,
        *,
        system_prompt: str,
        grammar_analysis: GrammarAnalysis,
        coaching_context: dict[str, Any],
        request_id: str | None = None,
        fallback_response_factory: FallbackResponseFactory | None = None,
        usage_tracker=None,
    ) -> OpenAIServiceResult:
        response_length_preference = str(coaching_context.get("response_length_preference") or "SHORT").upper()
        if not self.is_configured:
            return self._fallback_result(
                fallback_response_factory=fallback_response_factory,
                grammar_analysis=grammar_analysis,
                request_id=request_id,
                attempts=0,
                error_type="built_in_coach",
                error_message="Using the built-in English coach; no external AI key is configured.",
                response_length_preference=response_length_preference,
                local_primary=True,
            )

        input_text = self._build_user_prompt(
            grammar_analysis=grammar_analysis,
            coaching_context=coaching_context,
        )
        request_payload: dict[str, Any] = {
            "model": self._model,
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": input_text},
            ],
            "temperature": 0.4,
        }
        max_output_tokens = self._max_output_tokens(response_length_preference)
        if self._is_groq:
            # Groq still accepts max_tokens, but documents max_completion_tokens as its replacement.
            request_payload["max_completion_tokens"] = max_output_tokens
        else:
            # Preserve the established OpenAI/OpenRouter request shape for their existing models.
            request_payload["max_tokens"] = max_output_tokens
        if self._is_groq_gpt_oss:
            # GPT-OSS supports this strict schema and uses a separate reasoning field by default.
            # Exclude that field from the API response so only user-facing JSON can reach TTS.
            request_payload.update(
                {
                    "reasoning_effort": "low",
                    "response_format": self._groq_response_format(),
                    # This is a Groq extension rather than a typed OpenAI SDK field.
                    # extra_body forwards it to Groq without the installed SDK rejecting it.
                    "extra_body": {"include_reasoning": False},
                }
            )
        max_attempts = max(1, min(self._max_retries + 1, 6))
        reservation = None
        if usage_tracker is not None:
            # Byte length is a conservative estimate for common byte-based tokenizers.
            # Provider-reported usage replaces the final attempt estimate at settlement.
            input_bytes = sum(len(str(m["content"]).encode("utf-8")) for m in request_payload["messages"])
            reservation = usage_tracker.reserve(
                tokens_per_attempt=input_bytes + 256 + max_output_tokens,
                max_attempts=max_attempts,
                provider="colab-relay" if self._relay_enabled else (urlsplit(self._base_url).hostname or "api.openai.com"),
                model=self._model,
                lease_seconds=(min(self._timeout_seconds, 120.0) + self.MAX_RETRY_AFTER_SECONDS + 5) * max_attempts + 30,
            )
            if reservation is None:
                return self._fallback_result(
                    fallback_response_factory=fallback_response_factory,
                    grammar_analysis=grammar_analysis, request_id=request_id, attempts=0,
                    error_type="usage_quota", error_message="AI usage budget is unavailable.",
                    response_length_preference=response_length_preference,
                )
            max_attempts = reservation.attempts
        last_error: Exception | None = None
        total_started_at = time.perf_counter()

        self._log(
            logging.INFO,
            "openai_request_begin",
            request_id=request_id,
            model=self._model,
            max_attempts=max_attempts,
            recent_history_messages=len(coaching_context.get("recent_conversation") or []),
            original_message_chars=len(grammar_analysis.original_message),
            input_chars=len(input_text),
            expected_schema=list(self.REQUIRED_KEYS),
        )

        attempts_made = 0
        reported_usage = None
        try:
            for attempt in range(1, max_attempts + 1):
                reported_usage = None
                attempts_made = attempt
                started_at = time.perf_counter()
                try:
                    self._log(
                        logging.INFO,
                        "openai_request_attempt",
                        request_id=request_id,
                        attempt=attempt,
                        max_attempts=max_attempts,
                        model=self._model,
                        payload=self._safe_payload_for_logs(request_payload),
                    )
                    if self._relay_enabled:
                        from app.services.colab_relay import relay
                        call = relay.generate(request_payload["messages"], max_output_tokens)
                    else:
                        call = self._client.chat.completions.create(**request_payload)
                    response = await asyncio.wait_for(call, timeout=min(self._timeout_seconds, 120.0) + 1)
                    duration_ms = self._elapsed_ms(started_at)
                    raw_text = self._remove_reasoning_markup(self._extract_response_text(response)).strip()
                    learning_response = self._parse_learning_response(
                        raw_text,
                        grammar_analysis=grammar_analysis,
                        response_length_preference=response_length_preference,
                        coaching_context=coaching_context,
                    )
                    usage = self._usage_to_dict(getattr(response, "usage", None))
                    reported_usage = usage

                    choices = getattr(response, "choices", None) or []
                    self._log(
                        logging.INFO,
                        "openai_response_success",
                        request_id=request_id,
                        attempt=attempt,
                        response_id=getattr(response, "id", None),
                        response_status=getattr(choices[0], "finish_reason", None) if choices else None,
                        response_model=getattr(response, "model", None),
                        provider_duration_ms=duration_ms,
                        total_duration_ms=self._elapsed_ms(total_started_at),
                        usage=usage,
                        output_chars=len(raw_text),
                        parsed_keys=list(learning_response.keys()),
                    )

                    return OpenAIServiceResult(
                        text=learning_response["reply"],
                        source="openai_compatible_chat_completions",
                        fallback_used=False,
                        attempts=attempt,
                        model=getattr(response, "model", None) or self._model,
                        learning_response=learning_response,
                        response_id=getattr(response, "id", None),
                        response_status=getattr(choices[0], "finish_reason", None) if choices else None,
                        usage=usage,
                    )
                except Exception as exc:
                    last_error = exc
                    duration_ms = self._elapsed_ms(started_at)
                    retryable = self._is_retryable_error(exc)
                    provider_error = self._safe_provider_error_details(
                        exc,
                        sensitive_values=(
                            grammar_analysis.original_message,
                            *self._recent_message_texts(coaching_context),
                        ),
                    )
                    provider_failure_shape = self._safe_failed_generation_shape(exc)
                    retry_delay = (
                        self._retry_delay_seconds(attempt, exc)
                        if retryable and attempt < max_attempts
                        else None
                    )
                    self._log(
                        logging.WARNING if retryable and attempt < max_attempts else logging.ERROR,
                        "openai_request_error",
                        request_id=request_id,
                        attempt=attempt,
                        max_attempts=max_attempts,
                        retryable=retryable,
                        retry_scheduled=retry_delay is not None,
                        duration_ms=duration_ms,
                        error_type=exc.__class__.__name__,
                        status_code=getattr(exc, "status_code", None),
                        fallback_reason=self._fallback_reason(exc),
                        provider_error_code=provider_error["code"],
                        provider_error_param=provider_error["param"],
                        provider_error_message=provider_error["message"],
                        provider_failure_shape=provider_failure_shape,
                    )
                    if retry_delay is None:
                        break
                    await asyncio.sleep(retry_delay)

            self._log(
                logging.INFO,
                "openai_fallback_selected",
                request_id=request_id,
                attempts=attempts_made,
                total_duration_ms=self._elapsed_ms(total_started_at),
                error_type=last_error.__class__.__name__ if last_error else "unknown_error",
                fallback_reason=self._fallback_reason(last_error),
            )
            return self._fallback_result(
                fallback_response_factory=fallback_response_factory,
                grammar_analysis=grammar_analysis,
                request_id=request_id,
                attempts=attempts_made,
                error_type=last_error.__class__.__name__ if last_error else "unknown_error",
                error_message="The configured AI provider could not complete the request.",
                response_length_preference=response_length_preference,
            )
        finally:
            if usage_tracker is not None and reservation is not None:
                usage_tracker.finish(reservation, attempts_made, reported_usage)

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()

    def _fallback_result(
        self,
        *,
        fallback_response_factory: FallbackResponseFactory | None,
        grammar_analysis: GrammarAnalysis,
        request_id: str | None,
        attempts: int,
        error_type: str,
        error_message: str,
        response_length_preference: str,
        local_primary: bool = False,
    ) -> OpenAIServiceResult:
        learning_response = (
            fallback_response_factory()
            if fallback_response_factory is not None
            else {
                "correction": grammar_analysis.corrected_sentence,
                "explanation": "I corrected the sentence locally because the online English coach is unavailable.",
                "reply": "I am still here with you. Let us keep practicing step by step.",
                "suggested_topic": "Can you write one more sentence about this?",
            }
        )
        learning_response = self._normalize_learning_response(
            learning_response,
            grammar_analysis=grammar_analysis,
            response_length_preference=response_length_preference,
        )
        self._log(
            logging.INFO,
            "built_in_coach_response" if local_primary else "openai_fallback_response",
            request_id=request_id,
            attempts=attempts,
            error_type=error_type,
            response_field_count=len(learning_response),
        )
        return OpenAIServiceResult(
            text=learning_response["reply"],
            source="rules_based" if local_primary else "rules_based_fallback",
            fallback_used=True,
            attempts=attempts,
            model="confidence-coach-rules",
            learning_response=learning_response,
            error_type=None if local_primary else error_type,
            error_message=None if local_primary else error_message,
        )

    def _retry_delay_seconds(self, attempt: int, exc: Exception | None = None) -> float | None:
        retry_after = self._retry_after_seconds(exc)
        if retry_after is not None:
            # Never retry before the provider's window; if it is longer than our latency
            # budget, return the rules-based reply instead of sending another request.
            return retry_after if retry_after <= self.MAX_RETRY_AFTER_SECONDS else None
        exponential_delay = self._retry_base_delay_seconds * (2 ** (attempt - 1))
        jitter = random.uniform(0, self._retry_base_delay_seconds)
        return min(exponential_delay + jitter, self.MAX_RETRY_AFTER_SECONDS)

    @staticmethod
    def _retry_after_seconds(exc: Exception | None) -> float | None:
        response = getattr(exc, "response", None)
        headers = getattr(response, "headers", None)
        if headers is None:
            return None
        value = headers.get("retry-after")
        if value is None:
            return None
        try:
            return max(0.0, float(value))
        except (TypeError, ValueError):
            try:
                retry_at = parsedate_to_datetime(str(value))
                if retry_at.tzinfo is None:
                    retry_at = retry_at.replace(tzinfo=timezone.utc)
                return max(0.0, (retry_at - datetime.now(timezone.utc)).total_seconds())
            except (TypeError, ValueError, OverflowError):
                return None

    @staticmethod
    def _is_retryable_error(exc: Exception) -> bool:
        # Retain the bounded 429 retry and retry Groq's known transient JSON-generation
        # rejection once. Other failures may have consumed a billable completion.
        if isinstance(exc, RateLimitError):
            return True
        if not isinstance(exc, APIStatusError):
            return False
        if exc.status_code == 429:
            return True
        return exc.status_code == 400 and OpenAIService._provider_error_code(exc) == "json_validate_failed"

    @staticmethod
    def _provider_error_code(exc: Exception) -> str | None:
        body = getattr(exc, "body", None)
        details: Any = body.get("error", body) if isinstance(body, dict) else None
        if not isinstance(details, dict):
            return None
        code = details.get("code")
        return str(code) if code is not None else None

    @staticmethod
    def _build_user_prompt(
        *,
        grammar_analysis: GrammarAnalysis,
        coaching_context: dict[str, Any],
    ) -> str:
        style = str(coaching_context.get("conversation_style") or "natural_conversation")
        correction_requested = bool(coaching_context.get("correction_requested"))
        if style == "correction_practice":
            style_instruction = "Correction practice is active: explain meaningful grammar errors clearly. Surface punctuation may be included because the learner chose this mode."
        elif style == "english_coaching":
            style_instruction = "English coaching is active: keep the reply conversational and add only a useful, selective correction or vocabulary note. Ignore punctuation-only differences."
        else:
            style_instruction = (
                "Natural conversation is active: answer the user's meaning first. Greet greetings, answer questions, "
                "engage with their topic, and ask a relevant follow-up when useful. Do not correct punctuation, "
                "capitalization, fragments, informal speech, or ASR formatting. Use empty correction and explanation "
                "strings when there is no meaningful issue."
            )
        if correction_requested:
            style_instruction += " The user explicitly requested correction this turn."
        grammar_note = (
            f"Backend meaningful correction candidate: {grammar_analysis.corrected_sentence}"
            if grammar_analysis.has_grammar_mistakes
            else "Backend found no meaningful grammar issue; do not invent a correction."
        )
        latest_message_words = grammar_analysis.original_message.split()
        ambiguity_instruction = (
            "This is a one-word message. If its meaning or whether it is a name is uncertain, ask a neutral clarification; do not assume it names the user."
            if len(latest_message_words) == 1 and len(latest_message_words[0]) >= 3
            else ""
        )
        return "\n".join(
            [
                f"Grammar mistakes detected: {grammar_analysis.has_grammar_mistakes}",
                style_instruction,
                "Detected mistake categories:",
                json.dumps(grammar_analysis.detected_mistakes, ensure_ascii=False),
                "Recent conversation for continuity only; do not let an old topic override a new user turn:",
                json.dumps(coaching_context.get("recent_conversation") or [], ensure_ascii=False, default=str),
                "Latest user message — respond to this message first:",
                grammar_analysis.original_message,
                ambiguity_instruction,
                grammar_note,
                "Original user message:",
                grammar_analysis.original_message,
                "Backend corrected sentence:",
                grammar_analysis.corrected_sentence,
                "Coaching context:",
                json.dumps(coaching_context, ensure_ascii=False, default=str),
                f"Response length preference: {coaching_context.get('response_length_preference', 'SHORT')}",
                f"Response length instruction: {coaching_context.get('response_length_instruction', 'SHORT: keep the full response under 60 words.')}",
                "Return strict JSON with correction, explanation, reply, suggested_topic, vocabulary, and confidence_tip.",
                "Return only user-facing coach content; do not include internal analysis or hidden reasoning.",
                "For SHORT mode, keep all JSON values together under 60 words.",
                "Keep reply concise. Use suggested_topic only for a useful contextual follow-up; otherwise leave it empty.",
                "Keep explanation to one sentence only when a correction is shown.",
                "The latest user message takes priority; if the topic changes, stop pursuing an unanswered older question.",
                "Avoid bullets, lectures, essays, long paragraphs, and repeated explanations.",
                "Turn to answer now — reply to this exact latest user message, not an earlier topic:",
                grammar_analysis.original_message,
            ]
        )

    @classmethod
    def _groq_response_format(cls) -> dict[str, Any]:
        # Groq has returned HTTP 400 json_validate_failed for valid strict-schema
        # requests in live coaching turns. JSON mode avoids the provider-side
        # schema rejection; _parse_learning_response validates and normalizes the
        # six-field app contract before any generated content is returned.
        return {"type": "json_object"}

    def _parse_learning_response(
        self,
        raw_text: str,
        *,
        grammar_analysis: GrammarAnalysis,
        response_length_preference: str,
        coaching_context: dict[str, Any] | None = None,
    ) -> LearningResponse:
        if not raw_text:
            raise OpenAIServiceEmptyResponseError("OpenAI returned an empty response.")
        try:
            parsed = json.loads(raw_text)
        except json.JSONDecodeError:
            match = re.search(r"\{[\s\S]*\}", raw_text)
            if not match:
                raise OpenAIServiceInvalidJSONError(f"OpenAI returned non-JSON text: {raw_text[:200]}")
            try:
                parsed = json.loads(match.group(0))
            except json.JSONDecodeError as exc:
                raise OpenAIServiceInvalidJSONError(f"OpenAI returned invalid JSON: {exc}") from exc
        if not isinstance(parsed, dict):
            raise OpenAIServiceInvalidJSONError("OpenAI JSON response was not an object.")
        invalid_fields = [
            key for key in self.REQUIRED_KEYS if key in parsed and not isinstance(parsed[key], str)
        ]
        if invalid_fields:
            # Do not stringify arbitrary provider values into coach speech/TTS.
            raise OpenAIServiceInvalidJSONError(
                "OpenAI JSON response fields must be strings: " + ", ".join(invalid_fields)
            )
        return self._normalize_learning_response(
            parsed,
            grammar_analysis=grammar_analysis,
            response_length_preference=response_length_preference,
            coaching_context=coaching_context or {},
        )

    def _normalize_learning_response(
        self,
        value: dict[str, Any],
        *,
        grammar_analysis: GrammarAnalysis,
        response_length_preference: str,
        coaching_context: dict[str, Any] | None = None,
    ) -> LearningResponse:
        reply = value.get("reply", value.get("final_reply", ""))
        suggested_topic = value.get("suggested_topic", value.get("suggested_follow_up_question", ""))
        context = coaching_context or {}
        style = str(context.get("conversation_style") or "natural_conversation")
        correction_requested = bool(context.get("correction_requested"))
        correction = self._short_text(value.get("correction"), 180)
        # Treat punctuation/capitalization-only rewrites as no correction in
        # natural conversation. A correction mode or explicit request opts in.
        meaningful_candidate = self._is_meaningful_rewrite(
            grammar_analysis.original_message, correction
        )
        correction_allowed = (
            grammar_analysis.has_grammar_mistakes
            or meaningful_candidate
            or style == "correction_practice"
            or correction_requested
        )
        used_local_correction = grammar_analysis.has_grammar_mistakes and not meaningful_candidate
        if not correction_allowed:
            correction = ""
        elif used_local_correction:
            correction = self._short_text(grammar_analysis.corrected_sentence, 180)

        explanation = (
            ""
            if not correction
            else self._default_explanation(grammar_analysis)
            if used_local_correction
            else self._first_sentence(value.get("explanation"), 160)
        )
        if correction and not explanation:
            explanation = self._default_explanation(grammar_analysis)
        normalized_reply = self._short_text(reply, 260)
        if not normalized_reply:
            raise OpenAIServiceEmptyResponseError("OpenAI returned a response without coach reply text.")
        normalized = {
            "correction": correction,
            "explanation": explanation,
            "reply": normalized_reply,
            "suggested_topic": self._as_question(suggested_topic) if self._short_text(suggested_topic, 140) else "",
            "vocabulary": self._first_sentence(value.get("vocabulary"), 140),
            "confidence_tip": self._first_sentence(value.get("confidence_tip"), 140),
        }
        if response_length_preference.upper() == "SHORT":
            return self._enforce_total_word_limit(normalized, 60)
        return normalized

    @staticmethod
    def _default_explanation(grammar_analysis: GrammarAnalysis) -> str:
        if not grammar_analysis.has_grammar_mistakes:
            return "Here is a more natural way to say it."
        if "verb_tense" in grammar_analysis.detected_mistakes:
            return "Use “went” for the past tense of “go.”"
        return "I corrected the main grammar or word choice issue."

    @staticmethod
    def _is_meaningful_rewrite(original: str, candidate: str) -> bool:
        if not candidate:
            return False

        def normalize(text: str) -> list[str]:
            value = text.casefold().replace("’", "'")
            equivalents = {
                r"\bi'm\b": "i am",
                r"\bim\b": "i am",
                r"\bdon't\b": "do not",
                r"\bdont\b": "do not",
                r"\bdoesn't\b": "does not",
                r"\bdoesnt\b": "does not",
                r"\bcan't\b": "cannot",
                r"\bcant\b": "cannot",
                r"\bwon't\b": "will not",
                r"\bwont\b": "will not",
                r"\bwanna\b": "want to",
                r"\bgonna\b": "going to",
                r"\bgotta\b": "have to",
                r"\bkinda\b": "kind of",
            }
            for pattern, replacement in equivalents.items():
                value = re.sub(pattern, replacement, value)
            return re.sub(r"[^\w\s']", "", value).split()

        return normalize(original) != normalize(candidate)

    @staticmethod
    def _short_text(value: Any, max_chars: int) -> str:
        text = " ".join(str(value or "").replace("\n", " ").split())
        if len(text) <= max_chars:
            return text
        truncated = text[: max_chars - 3].rsplit(" ", 1)[0].rstrip(".,;:")
        return (truncated or text[: max_chars - 3].rstrip()) + "..."

    @classmethod
    def _first_sentence(cls, value: Any, max_chars: int) -> str:
        text = cls._short_text(value, max_chars)
        match = re.search(r"^(.+?[.!?])(\s|$)", text)
        return match.group(1).strip() if match else text

    @classmethod
    def _as_question(cls, value: Any) -> str:
        text = cls._first_sentence(value, 140).rstrip(".!")
        if not text:
            return "Can you say one more sentence about that?"
        return text if text.endswith("?") else f"{text}?"

    @staticmethod
    def _max_output_tokens(preference: str) -> int:
        if preference == "DETAILED":
            return 650
        if preference == "MEDIUM":
            return 380
        return 220

    @staticmethod
    def _enforce_total_word_limit(value: LearningResponse, max_words: int) -> LearningResponse:
        words_used = 0
        limited_values: dict[str, str] = {}
        # Keep the actual conversational reply intact before optional coaching metadata.
        for key in ("reply", "correction", "explanation", "suggested_topic", "vocabulary", "confidence_tip"):
            words = str(value.get(key, "")).split()
            remaining = max_words - words_used
            if remaining <= 0:
                limited_values[key] = ""
                continue
            if len(words) > remaining:
                limited_values[key] = " ".join(words[:remaining]).rstrip(",;:") + "."
            else:
                limited_values[key] = value.get(key, "")
            words_used += len(str(limited_values[key]).split())
        return {key: limited_values.get(key, "") for key in OpenAIService.REQUIRED_KEYS}

    @staticmethod
    def _extract_response_text(response: Any) -> str:
        choices = getattr(response, "choices", None) or []
        if choices:
            content = getattr(getattr(choices[0], "message", None), "content", None)
            if isinstance(content, str):
                return content
            if isinstance(content, list):
                return "".join(
                    str(getattr(part, "text", "") or (part.get("text", "") if isinstance(part, dict) else ""))
                    for part in content
                )
        output_text = getattr(response, "output_text", None)
        if output_text:
            return str(output_text)
        parts: list[str] = []
        for output_item in getattr(response, "output", []) or []:
            for content_item in getattr(output_item, "content", []) or []:
                text = getattr(content_item, "text", None)
                if text:
                    parts.append(str(text))
        return "".join(parts)

    @staticmethod
    def _remove_reasoning_markup(value: str) -> str:
        """Strip common visible reasoning delimiters before parsing or returning coach text."""
        cleaned = re.sub(r"(?is)<think\b[^>]*>.*?</think\s*>", "", value)
        return re.sub(r"(?is)<analysis\b[^>]*>.*?</analysis\s*>", "", cleaned)

    @staticmethod
    def _usage_to_dict(usage: Any) -> dict[str, Any] | None:
        if usage is None:
            return None
        if hasattr(usage, "model_dump"):
            return usage.model_dump(mode="json")
        return {
            "input_tokens": getattr(usage, "input_tokens", getattr(usage, "prompt_tokens", None)),
            "output_tokens": getattr(usage, "output_tokens", getattr(usage, "completion_tokens", None)),
            "total_tokens": getattr(usage, "total_tokens", None),
        }

    @staticmethod
    def _safe_payload_for_logs(payload: dict[str, Any]) -> dict[str, Any]:
        return {
            "model": payload.get("model"),
            "temperature": payload.get("temperature"),
            "max_output_tokens": payload.get("max_completion_tokens", payload.get("max_tokens")),
            "response_format": (payload.get("response_format") or {}).get("type"),
            "system_prompt_chars": len(str((payload.get("messages") or [{}, {}])[0].get("content", ""))),
            "input_chars": len(str((payload.get("messages") or [{}, {}])[-1].get("content", ""))),
        }

    @staticmethod
    def _recent_message_texts(coaching_context: dict[str, Any]) -> tuple[str, ...]:
        recent = coaching_context.get("recent_conversation") or []
        return tuple(
            str(message.get("content", ""))
            for message in recent
            if isinstance(message, dict) and message.get("content")
        )

    @staticmethod
    def _fallback_reason(exc: Exception | None) -> str:
        if exc is None:
            return "unknown_provider_error"
        if isinstance(exc, RateLimitError):
            return "provider_rate_limited"
        if isinstance(exc, APITimeoutError):
            return "provider_timeout"
        status_code = getattr(exc, "status_code", None)
        if status_code == 400:
            return "provider_rejected_request"
        if status_code == 401 or status_code == 403:
            return "provider_auth_or_permission_error"
        if status_code is not None and int(status_code) >= 500:
            return "provider_server_error"
        if isinstance(exc, (OpenAIServiceEmptyResponseError, OpenAIServiceInvalidJSONError)):
            return "provider_response_validation_failed"
        if isinstance(exc, APIConnectionError):
            return "provider_connection_error"
        return "provider_request_failed"

    @staticmethod
    def _safe_provider_error_details(
        exc: Exception,
        *,
        sensitive_values: tuple[str, ...] = (),
    ) -> dict[str, str | None]:
        """Return concise provider diagnostics without logging credentials or chat content."""
        body = getattr(exc, "body", None)
        details: Any = body.get("error", body) if isinstance(body, dict) else None
        if isinstance(details, dict):
            raw_code = details.get("code")
            raw_param = details.get("param")
            raw_message = details.get("message")
        else:
            raw_code = getattr(exc, "code", None)
            raw_param = getattr(exc, "param", None)
            raw_message = getattr(exc, "message", None)

        def safe_identifier(value: Any) -> str | None:
            candidate = str(value).strip() if value is not None else ""
            if not candidate or len(candidate) > 80 or not re.fullmatch(r"[A-Za-z0-9_.:-]+", candidate):
                return None
            return candidate

        message = str(raw_message or "").replace("\r", " ").replace("\n", " ").replace("\t", " ")
        for sensitive_value in sorted((v for v in sensitive_values if v), key=len, reverse=True):
            message = re.sub(re.escape(sensitive_value), "[chat content redacted]", message, flags=re.IGNORECASE)
        message = re.sub(r"(?i)\bBearer\s+[^\s,;]+", "Bearer [redacted]", message)
        message = re.sub(r"(?i)\b(?:gsk_|sk-or-v1-|sk-)\w{8,}\b", "[credential redacted]", message)
        message = re.sub(r"https?://[^\s]+", "[url redacted]", message)
        message = " ".join(message.split())[:240]
        return {
            "code": safe_identifier(raw_code),
            "param": safe_identifier(raw_param),
            "message": message or None,
        }

    @staticmethod
    def _safe_failed_generation_shape(exc: Exception) -> dict[str, Any] | None:
        """Describe provider-rejected output structure without logging generated text."""
        body = getattr(exc, "body", None)
        details: Any = body.get("error", body) if isinstance(body, dict) else None
        if not isinstance(details, dict) or not isinstance(details.get("failed_generation"), str):
            return None

        generated = details["failed_generation"]
        shape: dict[str, Any] = {"chars": len(generated)}
        try:
            value = json.loads(generated)
        except json.JSONDecodeError as parse_error:
            shape.update(
                {
                    "json_valid": False,
                    "parse_error": parse_error.msg[:80],
                    "parse_position": parse_error.pos,
                }
            )
            return shape

        if not isinstance(value, dict):
            shape.update({"json_valid": True, "top_level_type": type(value).__name__})
            return shape

        expected = set(OpenAIService.REQUIRED_KEYS)
        shape.update(
            {
                "json_valid": True,
                "top_level_type": "object",
                "missing_fields": sorted(expected - set(value)),
                "unexpected_fields": sorted(str(key)[:40] for key in set(value) - expected),
                "non_string_fields": sorted(
                    str(key) for key in set(value) & expected if not isinstance(value.get(key), str)
                ),
            }
        )
        return shape

    @staticmethod
    def _elapsed_ms(started_at: float) -> int:
        return int((time.perf_counter() - started_at) * 1000)

    @staticmethod
    def _log(level: int, event: str, **fields: Any) -> None:
        logger.log(level, json.dumps({"event": event, **fields}, ensure_ascii=False, default=str))


class OpenAIServiceEmptyResponseError(RuntimeError):
    pass


class OpenAIServiceInvalidJSONError(RuntimeError):
    pass

