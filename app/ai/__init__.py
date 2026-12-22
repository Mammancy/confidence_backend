"""AI integration components.

Exports are resolved lazily so general FastAPI startup does not import the
OpenAI SDK until an OpenAI-backed feature is actually used.
"""

__all__ = [
    "OpenAIClient",
    "OpenAIService",
    "OpenAIServiceResult",
    "BuiltInCoachEngine",
]


def __getattr__(name: str):
    if name in {"OpenAIClient", "OpenAIService", "OpenAIServiceResult"}:
        from app.ai.openai_service import OpenAIService, OpenAIServiceResult

        values = {
            "OpenAIClient": OpenAIService,
            "OpenAIService": OpenAIService,
            "OpenAIServiceResult": OpenAIServiceResult,
        }
        return values[name]

    if name == "BuiltInCoachEngine":
        from app.ai.built_in_coach import BuiltInCoachEngine

        return BuiltInCoachEngine

    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
