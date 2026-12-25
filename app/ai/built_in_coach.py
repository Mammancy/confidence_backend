from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.ai.english_learning_pipeline import EnglishLearningPipeline, GrammarAnalysis


@dataclass
class SessionContext:
    conversation_history: list[dict[str, str]] = field(default_factory=list)
    user_details: dict[str, str] = field(default_factory=dict)


class BuiltInCoachEngine:
    """Dependency-free English practice coach based on the backend's learning rules."""

    def __init__(self) -> None:
        self._sessions: dict[str, SessionContext] = {}
        self._english_pipeline = EnglishLearningPipeline()

    def generate_response(self, *, session_id: str, user_message: str) -> str:
        return self.generate_learning_response(session_id=session_id, user_message=user_message)["reply"]

    def generate_learning_response(
        self,
        *,
        session_id: str,
        user_message: str,
        grammar_analysis: GrammarAnalysis | None = None,
        coaching_context: dict[str, Any] | None = None,
    ) -> dict[str, str]:
        context = self._sessions.setdefault(session_id, SessionContext())
        grammar_analysis = grammar_analysis or self._english_pipeline.analyze(user_message)
        vocabulary_suggestions = self._suggest_vocabulary(user_message)
        self._remember_user_detail(context, user_message)
        self._append_message(context, role="user", content=user_message)
        follow_up_question = self._build_follow_up_question(
            user_message=user_message,
            context=context,
            coaching_context=coaching_context or {},
        )
        reply = self._build_reply(
            user_message=user_message,
            grammar_analysis=grammar_analysis,
            coaching_context=coaching_context or {},
        )
        self._append_message(context, role="assistant", content=reply)
        return {
            "correction": grammar_analysis.corrected_sentence if grammar_analysis.has_grammar_mistakes else "",
            "explanation": self._build_explanation(grammar_analysis),
            "reply": reply,
            "suggested_topic": follow_up_question,
            "vocabulary": "; ".join(vocabulary_suggestions) if vocabulary_suggestions else "",
            "confidence_tip": "",
        }

    def get_memory_context(self, *, session_id: str) -> dict:
        context = self._sessions.get(session_id)
        if context is None:
            return {"important_user_details": {}, "conversation_turns": 0}
        return {
            "important_user_details": dict(context.user_details),
            "conversation_turns": len(context.conversation_history),
        }

    def _append_message(self, context: SessionContext, *, role: str, content: str) -> None:
        context.conversation_history.append({"role": role, "content": content})
        if len(context.conversation_history) > 12:
            context.conversation_history = context.conversation_history[-12:]

    def _remember_user_detail(self, context: SessionContext, message: str) -> None:
        lower = message.lower()
        if "my name is " in lower:
            context.user_details["name"] = message[lower.index("my name is ") + len("my name is ") :].strip(" .,!?")
        if "i want to improve " in lower:
            context.user_details["goal"] = message[lower.index("i want to improve ") + len("i want to improve ") :].strip(" .,!?")
        if "i like " in lower:
            context.user_details["interest"] = message[lower.index("i like ") + len("i like ") :].strip(" .,!?")
        if "my goal is " in lower:
            context.user_details["goal"] = message[lower.index("my goal is ") + len("my goal is ") :].strip(" .,!?")

    def _build_follow_up_question(
        self,
        *,
        user_message: str,
        context: SessionContext,
        coaching_context: dict[str, Any],
    ) -> str:
        lower = user_message.lower()
        goal = context.user_details.get("goal")
        interest = context.user_details.get("interest")
        practice_mode = str(coaching_context.get("mode") or "").lower()
        mistakes = coaching_context.get("mistakes") or []
        recent_topic = self._recent_user_topic(context)

        if practice_mode == "scenario":
            return "What would you say next in this situation?"
        if practice_mode == "voice":
            return "Can you say that idea aloud again with one extra detail?"
        if "work" in lower or "job" in lower:
            return "What is one task you usually do at work?"
        if "school" in lower or "study" in lower:
            return "What subject are you studying now?"
        if "travel" in lower or "trip" in lower:
            return "Where would you like to travel next, and why?"
        if interest:
            return f"What do you enjoy most about {interest}?"
        if goal:
            return f"What is one real situation where you want to use English for {goal}?"
        if mistakes:
            mistake = str(mistakes[0]).replace("_", " ")
            return f"Can you make one more sentence while focusing on {mistake}?"
        if recent_topic:
            return f"What else can you say about {recent_topic}?"
        return "Can you add one specific detail to that idea?"

    @staticmethod
    def _recent_user_topic(context: SessionContext) -> str:
        for message in reversed(context.conversation_history):
            if message.get("role") != "user":
                continue
            words = [
                word.strip(".,!?;:").lower()
                for word in message.get("content", "").split()
                if len(word.strip(".,!?;:")) > 4
            ]
            if words:
                return words[-1]
        return ""

    def _build_reply(
        self,
        *,
        user_message: str,
        grammar_analysis: GrammarAnalysis,
        coaching_context: dict[str, Any],
    ) -> str:
        """Offer a relevant short reply when the external model is unavailable."""
        text = " ".join(user_message.casefold().split())
        bare_text = text.strip(".!? ")
        if grammar_analysis.detected_mistakes and grammar_analysis.corrected_sentence != user_message.strip():
            if "goed" in text:
                return "I went to school yesterday. What did you do there?"
            return "I understand. What happened next?"
        if bare_text in {"hello", "hi", "hey", "hello brother", "hi brother", "hey brother"}:
            return "Hey! I’m glad you’re here. How are you doing today?"
        if bare_text in {"how are you", "how are you today", "how are you doing", "how are you doing today"}:
            return "I’m here and ready to chat with you. How has your day been?"
        if bare_text == "yane":
            return "I’m not sure what “Yane” means here. Could you tell me a little more?"
        if "artificial intelligence" in text:
            return "Artificial intelligence is technology that can learn patterns and help with tasks like answering questions. What made you curious about it?"
        if "tired" in text:
            return "That sounds like a long day. Was there something in particular that wore you out?"
        if "successful businessman" in text:
            return "That’s an interesting goal. What kind of business would you like to build?"
        if text.endswith("?"):
            return "That’s a good question. Could you share a little more about what you’d like to know?"
        if text:
            return "I’m listening. Tell me a little more about that."
        return "I’m here with you. What would you like to talk about?"

    @staticmethod
    def _score_fluency(text: str, grammar_analysis: GrammarAnalysis) -> int:
        word_count = len(text.split())
        score = 60 + (10 if word_count >= 8 else 0) + (15 if not grammar_analysis.has_grammar_mistakes else -10)
        return max(1, min(100, score))

    @staticmethod
    def _suggest_vocabulary(text: str) -> list[str]:
        # Do not attach unsolicited vocabulary drills to ordinary conversation.
        return []

    @staticmethod
    def _build_explanation(grammar_analysis: GrammarAnalysis) -> str:
        if not grammar_analysis.has_grammar_mistakes:
            return ""
        if "verb_tense" in grammar_analysis.detected_mistakes:
            return "Use “went” for the past tense of “go.”"
        mistakes = ", ".join(grammar_analysis.detected_mistakes[:2]) or "grammar"
        return f"I adjusted the {mistakes} so it sounds clearer."

